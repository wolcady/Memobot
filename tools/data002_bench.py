"""MQTP DATA-002: Binance USD-M WebSocket istemci / kütüphane karşılaştırması (salt ölçüm; botu değiştirmez).

İki aşama, aynı mesaj kümesiyle (sentetik ya da --raw ile botun kendi ham kayıtları):

1) decode  : metin çerçeve -> botun kullanabileceği kayıt. Mesaj başına CPU (µs).
             native        = data_agent.normalize.ws_to_rec (stdlib json) + derinlikte LocalBook uygulaması
             native+orjson = aynı yol, json.loads yerine orjson.loads
             native+msgspec= aynı yol, json.loads yerine msgspec.json.decode
             ccxt          = ccxt.pro binanceusdm.handle_message (birleşik model, emir defteri dahil)
             cryptofeed    = cryptofeed BinanceFutures.message_handler (Decimal, emir defteri dahil)
             binance_sdk   = resmi binance-sdk-derivatives-trading-usds-futures: json.loads + json.dumps +
                             pydantic model_validate_json (SDK'nın kendi yolu)
2) transport: yerel TLS WebSocket sunucusu (ayrı süreç) aynı çerçeveleri en hızlı biçimde yollar; her istemci
             ayrı süreçte alır, metne çevirir ve sayar. Mesaj başına CPU (µs), mesaj/sn ve tepe RAM.
             native (data_agent.ws.WSClient) / websockets / aiohttp (ccxt ve resmi SDK'nın taşıyıcısı) / picows

Ağ yok, anahtar yok, emir yok. Bulunmayan kütüphane "kurulu değil" diye yazılır, sonuç uydurulmaz.

  pip install -r requirements-bench.txt
  python -m tools.data002_bench [--n 50000] [--raw <ham kayıt klasörü>] [--skip-transport] [--out dosya.json]

Not: Mutlak sayılar makineye bağlıdır; karar GÖRELİ sıralamaya göre verilir (MQTP_DONANIM.md).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import glob
import gzip
import hashlib
import json
import os
import platform
import random
import ssl
import subprocess
import sys
import tempfile
import time

VERSION = "1.0.0"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SYMS = ("BTCUSDT", "ETHUSDT")
# Gözlenen public bağlantı karışımı (BTC/ETH: bookTicker baskın; derinlik @100ms; aggTrade; markPrice@1s; kline)
MIX = (("bookTicker", 0.62), ("aggTrade", 0.25), ("depth", 0.10), ("markPrice", 0.02), ("kline", 0.01))


# ----------------------------------------------------------------------------------------------- corpus
def synthetic(n: int, seed: int = 7) -> list[str]:
    rnd = random.Random(seed)
    now = 1_796_000_000_000
    kinds, weights = zip(*MIX)
    u = {s: 100 for s in SYMS}
    seq = {s: 1_000 for s in SYMS}
    out = []
    for i in range(n):
        s = SYMS[i % 2]
        base = 97_000.0 if s == "BTCUSDT" else 3_400.0
        px = lambda k=0.0: f"{base * (1 + rnd.uniform(-1e-4, 1e-4)) + k:.2f}"
        qty = lambda: f"{rnd.uniform(0.001, 5):.3f}"
        k = rnd.choices(kinds, weights)[0]
        t = now + i
        seq[s] += 1
        if k == "bookTicker":
            st, d = f"{s.lower()}@bookTicker", {"e": "bookTicker", "u": seq[s], "s": s, "b": px(), "B": qty(),
                                               "a": px(0.1), "A": qty(), "T": t, "E": t}
        elif k == "aggTrade":
            st, d = f"{s.lower()}@aggTrade", {"e": "aggTrade", "E": t, "a": seq[s], "s": s, "p": px(), "q": qty(),
                                             "f": seq[s], "l": seq[s], "T": t, "m": bool(i % 2)}
        elif k == "depth":
            pu, u[s] = u[s], u[s] + rnd.randint(1, 30)
            # sabit orta fiyat çevresinde, kesişmeyen seviyeler (geçerli defter; kesişme defteri geçersiz kılardı)
            lv = lambda side: [[f"{base + (-(0.5 + j * 0.1) if side == 'b' else 0.5 + j * 0.1):.2f}",
                                qty() if rnd.random() > .2 else "0.000"] for j in range(rnd.randint(5, 40))]
            st, d = f"{s.lower()}@depth@100ms", {"e": "depthUpdate", "E": t, "T": t, "s": s, "U": pu + 1,
                                                  "u": u[s], "pu": pu, "b": lv("b"), "a": lv("a")}
        elif k == "markPrice":
            st, d = f"{s.lower()}@markPrice@1s", {"e": "markPriceUpdate", "E": t, "s": s, "p": px(), "i": px(),
                                                   "P": px(), "r": "0.00010000", "T": now + 3_600_000}
        else:
            bo = now - now % 900_000
            st, d = f"{s.lower()}@kline_15m", {"e": "kline", "E": t, "s": s, "k": {
                "t": bo, "T": bo + 899_999, "s": s, "i": "15m", "f": 1, "L": 2, "o": px(), "c": px(), "h": px(1),
                "l": px(-1), "v": "10.5", "n": 5, "x": False, "q": "1000", "V": "5", "Q": "500", "B": "0"}}
        out.append(json.dumps({"stream": st, "data": d}, separators=(",", ":")))
    return out


def from_raw(root: str, n: int) -> list[str]:
    """Botun ham kayıtlarından (rawstore gzip JSON-satır) yalnız ws.* veri çerçeveleri."""
    out = []
    for f in sorted(glob.glob(os.path.join(root, "**", "*.jsonl.gz"), recursive=True)):
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                d = json.loads(line)
                if str(d.get("channel", "")).startswith("ws.") and d.get("payload_text"):
                    out.append(d["payload_text"])
                    if len(out) >= n:
                        return out
    return out


def corpus_stats(frames: list[str]) -> dict:
    c = {}
    for t in frames:
        e = json.loads(t).get("data", {}).get("e") or "bookTicker"
        c[e] = c.get(e, 0) + 1
    return {"n": len(frames), "avg_bytes": round(sum(map(len, frames)) / max(1, len(frames))), "events": c}


# ----------------------------------------------------------------------------------------------- decode
def _snapshot_seed(frames):
    first = {}
    for t in frames:
        d = json.loads(t)["data"]
        if d.get("e") == "depthUpdate" and d["s"] not in first:
            first[d["s"]] = d["U"]              # anlık görüntü kimliği = ilk olayın U'su (U <= lid <= u)
    return first


def dec_native(frames, out=None):
    from data_agent import normalize as N
    from data_agent.book import LocalBook
    books = {}
    for s, lid in _snapshot_seed(frames).items():
        b = LocalBook()
        b.on_snapshot({"lastUpdateId": lid, "bids": [["1", "1"]], "asks": [["999999", "1"]]}, 0)
        books[s] = b
    if out is not None:
        out["books"] = books

    def run():
        for i, t in enumerate(frames):
            r = N.ws_to_rec(t, 0, i, "public")
            if r is not None and r.channel == "ws.depth":
                books[r.symbol].on_event(r.payload, 0)
    return run


def _time(factory, frames, reps=3) -> float:
    """factory() her tekrarda TAZE durum (defter vb.) kurar ve çalıştırılacak işlevi döndürür; yalnız o işlev ölçülür.
    (Aynı durumla tekrar koşmak defteri sıra boşluğuna düşürür ve ucuz yolu ölçerdi.)"""
    best = None
    for _ in range(reps):
        fn = factory()
        a, w = time.process_time(), time.perf_counter()
        fn()
        dt, dw = time.process_time() - a, time.perf_counter() - w
        if dt < 0.05:                       # Windows'ta process_time ~15,6 ms adımlı: kısa koşuda duvar saati
            dt = dw
        best = dt if best is None else min(best, dt)
    return round(best / len(frames) * 1e6, 2)


def bench_native(frames, loads=None, label="native") -> dict:
    from data_agent import normalize as N
    orig = N.json
    try:
        if loads is not None:
            N.json = type("J", (), {"loads": staticmethod(loads)})
        o = {}
        us = _time(lambda: dec_native(frames, o), frames)
        return {"name": label, "us_per_msg": us,
                "book_levels": {k: len(b.bids) + len(b.asks) for k, b in o["books"].items()},
                "book_state": {k: b.status()["state"] for k, b in o["books"].items()}}
    finally:
        N.json = orig


def bench_ccxt(frames) -> dict:
    import ccxt.pro as cp

    class Client:
        url = "wss://fstream.binance.com/stream"
        subscriptions, futures = {}, {}

        def resolve(self, *a, **k):
            return None

        def reject(self, *a, **k):
            return None
    errs, last = {}, {}

    def factory():
        ex = cp.binanceusdm()
        cl = Client()
        for s, lid in _snapshot_seed(frames).items():
            ob = ex.order_book({})
            ob.reset({"bids": [[1.0, 1.0]], "asks": [[999999.0, 1.0]], "nonce": lid, "timestamp": 0,
                      "datetime": None, "symbol": s})
            ex.orderbooks[s] = ob
            ex.orderbooks[f"{s[:-4]}/USDT:USDT"] = ob
        last["ex"] = ex

        def run():
            for t in frames:
                try:
                    ex.handle_message(cl, json.loads(t))
                except Exception as e:      # noqa: BLE001 - ölçüm; hata türü raporlanır
                    errs[type(e).__name__] = errs.get(type(e).__name__, 0) + 1
        return run
    us = _time(factory, frames)
    lv = {k: len(v["bids"]) + len(v["asks"]) for k, v in last["ex"].orderbooks.items() if "/" in k}
    return {"name": "ccxt", "us_per_msg": us, "errors": errs, "version": __import__("ccxt").__version__,
            "book_levels": lv}


def bench_cryptofeed(frames) -> dict:
    from decimal import Decimal
    from cryptofeed.exchanges.binance_futures import BinanceFutures
    from cryptofeed.defines import TICKER, TRADES, L2_BOOK, FUNDING, CANDLES
    from cryptofeed.symbols import Symbol, Symbols
    from cryptofeed.types import OrderBook
    std = {s: Symbol(s[:-4], "USDT", type="perpetual").normalized for s in SYMS}
    Symbols.set(BinanceFutures.id, {v: k for k, v in std.items()}, {})      # ağsız: sembol tablosu elle

    async def cb(*a, **k):
        return None

    class Conn:
        uuid = "bench"
    errs, last = {}, {}

    def factory():
        chans = [TICKER, TRADES, L2_BOOK, FUNDING, CANDLES]
        f = BinanceFutures(symbols=list(std.values()), channels=chans, callbacks={c: cb for c in chans})
        for s, lid in _snapshot_seed(frames).items():
            p = std[s]
            f._l2_book[p] = OrderBook(f.id, p, max_depth=f.max_depth)
            f._l2_book[p].book.bids[Decimal(1)] = Decimal(1)
            f._l2_book[p].book.asks[Decimal(999999)] = Decimal(1)
            f.last_update_id[p] = lid
        last["f"] = f

        async def go():
            for t in frames:
                try:
                    await f.message_handler(t, Conn(), 0.0)
                except Exception as e:      # noqa: BLE001
                    errs[type(e).__name__] = errs.get(type(e).__name__, 0) + 1
        return lambda: asyncio.run(go())
    us = _time(factory, frames)
    lv = {p: len(b.book.bids) + len(b.book.asks) for p, b in last["f"]._l2_book.items()}
    gaps = getattr(last["f"], "book_sync_stats", {}).get("gap_resets")
    from importlib.metadata import version
    return {"name": "cryptofeed", "us_per_msg": us, "errors": errs, "version": version("cryptofeed"),
            "book_levels": lv, "gap_resets": gaps}


def bench_sdk(frames) -> dict:
    from binance_sdk_derivatives_trading_usds_futures.websocket_streams import models as M
    pick = {"bookTicker": M.IndividualSymbolBookTickerStreamsResponse, "aggTrade": M.AggregateTradeStreamsResponse,
            "depthUpdate": M.DiffBookDepthStreamsResponse, "markPriceUpdate": M.MarkPriceStreamResponse,
            "kline": M.KlineCandlestickStreamsResponse}
    errs = {}

    def run():
        for t in frames:
            d = json.loads(t)["data"]
            try:
                pick[d.get("e") or "bookTicker"].model_validate_json(json.dumps(d))
            except Exception as e:          # noqa: BLE001
                errs[type(e).__name__] = errs.get(type(e).__name__, 0) + 1
    from importlib.metadata import version
    return {"name": "binance_sdk", "us_per_msg": _time(lambda: run, frames), "errors": errs,
            "version": version("binance-sdk-derivatives-trading-usds-futures"),
            "note": "yalnız ayrıştırma + doğrulama; emir defteri tutmaz (yerel defter yine bizde)"}


def decode_stage(frames) -> list[dict]:
    res = [bench_native(frames)]
    for name, mod, fn in (("native+orjson", "orjson", lambda m: m.loads),
                          ("native+msgspec", "msgspec", lambda m: __import__("msgspec.json").json.decode)):
        try:
            res.append(bench_native(frames, fn(__import__(mod)), name))
        except ImportError:
            res.append({"name": name, "error": "kurulu değil"})
    for fn, name in ((bench_ccxt, "ccxt"), (bench_cryptofeed, "cryptofeed"), (bench_sdk, "binance_sdk")):
        try:
            res.append(fn(frames))
        except ImportError:
            res.append({"name": name, "error": "kurulu değil"})
        except Exception as e:              # noqa: BLE001 - uyarlayıcı kurulamadı: açıkça yaz
            res.append({"name": name, "error": f"{type(e).__name__}: {str(e)[:200]}"})
    base = res[0]["us_per_msg"]
    for r in res:
        if "us_per_msg" in r:
            r["x_native"] = round(r["us_per_msg"] / base, 2) if base else None
    return res


# ----------------------------------------------------------------------------------------------- transport
def _peak_rss_mb():
    if sys.platform.startswith("linux"):    # ru_maxrss exec öncesi ebeveynden taşınır; VmHWM bu sürecin kendisi
        for line in open("/proc/self/status"):
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024, 1)
    try:
        import resource
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(r / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)
    except ImportError:                     # Windows
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return round(c.PeakWorkingSetSize / 1048576, 1)


def _frame(text: str) -> bytes:
    b = text.encode()
    n = len(b)
    if n < 126:
        h = bytes([0x81, n])
    elif n < 65536:
        h = bytes([0x81, 126]) + n.to_bytes(2, "big")
    else:
        h = bytes([0x81, 127]) + n.to_bytes(8, "big")
    return h + b


def make_cert(d: str) -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime
    import ipaddress
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    cp, kp = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
    open(cp, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(kp, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cp, kp


def serve(blob_path: str, cert: str, key: str, port_file: str) -> None:
    """Ayrı süreç: her bağlantıya tüm çerçeveleri büyük parçalarla yollar, sonra kapanış çerçevesi."""
    blob = open(blob_path, "rb").read()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)

    async def handle(r, w):
        head = await r.readuntil(b"\r\n\r\n")
        k = [l.split(b":", 1)[1].strip() for l in head.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0]
        acc = base64.b64encode(hashlib.sha1(k + GUID.encode()).digest())
        w.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        for i in range(0, len(blob), 1 << 20):
            w.write(blob[i:i + (1 << 20)])
            await w.drain()
        w.write(b"\x88\x02\x03\xe8")
        await w.drain()
        try:
            await asyncio.wait_for(r.read(), 30)
        except Exception:                   # noqa: BLE001
            pass
        w.close()

    async def main():
        srv = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
        open(port_file, "w").write(str(srv.sockets[0].getsockname()[1]))
        async with srv:
            await srv.serve_forever()
    asyncio.run(main())


LAST = {}


def _mark():
    LAST["cpu"], LAST["wall"] = time.process_time(), time.perf_counter()


async def _client(kind: str, url: str, cafile: str, n: int) -> int:
    """Ölçüm son mesaj alındığı anda durur (_mark): kapanış el sıkışması beklemesi sayılmaz."""
    got = 0
    if kind == "native":
        from data_agent.ws import WSClient, WSClosed
        c = WSClient(url, use_env_proxy=False)
        await c.connect()
        try:
            while got < n:
                t = await c.recv()
                got += 1 if t else 0
                _mark()
        except WSClosed:
            pass
        await c.close()
    elif kind == "websockets":
        import websockets
        ctx = ssl.create_default_context(cafile=cafile)
        async with websockets.connect(url, ssl=ctx, max_size=None, proxy=None) as ws:
            try:
                async for t in ws:
                    got += 1
                    _mark()
                    if got >= n:
                        break
            except websockets.ConnectionClosed:
                pass
    elif kind == "aiohttp":
        import aiohttp
        ctx = ssl.create_default_context(cafile=cafile)
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(url, ssl=ctx, max_msg_size=0, autoping=True) as ws:
                async for m in ws:
                    if m.type == aiohttp.WSMsgType.TEXT:
                        got += 1
                        _mark()
                        if got >= n:
                            break
                    elif m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
    elif kind == "picows":
        from picows import ws_connect, WSListener, WSMsgType
        done = asyncio.get_running_loop().create_future()
        cnt = [0]

        class L(WSListener):
            def on_ws_frame(self, tr, fr):
                if fr.msg_type == WSMsgType.TEXT:
                    fr.get_payload_as_utf8_text()
                    cnt[0] += 1
                    _mark()
                    if cnt[0] >= n and not done.done():
                        done.set_result(None)
                elif fr.msg_type == WSMsgType.CLOSE:
                    tr.disconnect()
                    if not done.done():
                        done.set_result(None)
        ctx = ssl.create_default_context(cafile=cafile)
        tr, _ = await ws_connect(L, url, ssl_context=ctx, max_frame_size=1 << 30)
        await done
        tr.disconnect()
        got = cnt[0]
    return got


def client_main(kind, url, cafile, n) -> None:
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(k, None)
    os.environ["SSL_CERT_FILE"] = cafile          # native istemci varsayılan bağlamı kullanır
    __import__({"native": "data_agent.ws"}.get(kind, kind))   # içe aktarma maliyeti ölçüme girmesin
    a, w = time.process_time(), time.perf_counter()
    got = asyncio.run(_client(kind, url, cafile, n))
    cpu, wall = LAST.get("cpu", time.process_time()) - a, LAST.get("wall", time.perf_counter()) - w
    print(json.dumps({"name": kind, "received": got, "us_per_msg": round(cpu / max(1, got) * 1e6, 2),
                      "msgs_per_s": round(got / wall), "peak_rss_mb": _peak_rss_mb()}))


def transport_stage(frames, kinds=("native", "websockets", "aiohttp", "picows")) -> list[dict]:
    res = []
    with tempfile.TemporaryDirectory() as d:
        blob = os.path.join(d, "blob.bin")
        with open(blob, "wb") as f:
            for t in frames:
                f.write(_frame(t))
        cert, key = make_cert(d)
        pf = os.path.join(d, "port")
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([os.getcwd(), os.environ.get("PYTHONPATH", "")])}
        srv = subprocess.Popen([sys.executable, "-m", "tools.data002_bench", "--_serve", blob, cert, key, pf], env=env)
        try:
            for _ in range(200):
                if os.path.exists(pf) and open(pf).read():
                    break
                time.sleep(0.05)
            url = f"wss://localhost:{open(pf).read()}/stream"
            for k in kinds:
                p = subprocess.run([sys.executable, "-m", "tools.data002_bench", "--_client", k, url, cert,
                                    str(len(frames))], capture_output=True, text=True, timeout=600, env=env)
                try:
                    r = json.loads(p.stdout.strip().splitlines()[-1])
                    if r["received"] != len(frames):
                        r["warning"] = f"eksik mesaj: {r['received']}/{len(frames)}"
                except (IndexError, ValueError):
                    r = {"name": k, "error": (p.stderr.strip().splitlines() or ["?"])[-1][:200]}
                res.append(r)
        finally:
            srv.kill()
    base = next((r["us_per_msg"] for r in res if r["name"] == "native" and "us_per_msg" in r), None)
    for r in res:
        if base and "us_per_msg" in r:
            r["x_native"] = round(r["us_per_msg"] / base, 2)
    return res


# ----------------------------------------------------------------------------------------------- main
def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--_serve"]:
        serve(*argv[1:5])
        return 0
    if argv[:1] == ["--_client"]:
        client_main(argv[1], argv[2], argv[3], int(argv[4]))
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=50_000)
    ap.add_argument("--raw", default=None, help="botun ham kayıt klasörü (data/raw); yoksa sentetik")
    ap.add_argument("--skip-transport", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    frames = from_raw(a.raw, a.n) if a.raw else synthetic(a.n)
    rep = {"tool": "data002_bench", "version": VERSION, "at_ms": int(time.time() * 1000),
           "machine": {"python": platform.python_version(), "os": platform.platform(), "cpu": platform.processor(),
                       "cores": os.cpu_count()},
           "corpus": {"origin": "RAW" if a.raw else "SYNTHETIC_TEST_FIXTURE", **corpus_stats(frames)},
           "decode": decode_stage(frames)}
    if not a.skip_transport:
        rep["transport"] = transport_stage(frames)
    out = a.out or f"MQTP_DATA002_{time.strftime('%Y%m%d_%H%M')}.json"
    open(out, "w", encoding="utf-8").write(json.dumps(rep, ensure_ascii=False, indent=1))
    for st in ("decode", "transport"):
        for r in rep.get(st, []):
            print(f"{st:9} {r['name']:15} {r.get('us_per_msg', '-'):>8} µs  x{r.get('x_native', '-')}  "
                  f"{r.get('msgs_per_s', '')} {r.get('peak_rss_mb', '')} {r.get('error', '')} {r.get('errors', '')}")
    print(f"yazıldı: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
