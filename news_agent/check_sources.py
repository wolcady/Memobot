"""Check every news source once, against the real network, and report per source.

    python -m news_agent.check_sources --config config.yaml --report news_sources_report.json

For each source: network stage of any failure (proxy / dns / tls / tcp / http / timeout),
HTTP status, latency, ETag/Last-Modified presence, detected format, number of parsed
items, newest item time and its age, and whether the parser accepted the content.
Only real responses count; there is no fixture or mock path in this command.
Exit code: 0 all enabled sources OK, 1 some failed, 2 none reachable.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time

from data_agent import common as DC
from data_agent.config import load_config

from .parse import (ParseError, parse_binance_page, parse_feed, parse_fomc, parse_ics, parse_tether_page)
from .runner import http_get
from .sources import enabled_sources


def check(src, cfg) -> dict:
    ua = cfg.news.user_agent + (f" {cfg.news.contact}" if cfg.news.contact else "")
    p = http_get(src.url, ua, cfg.news.timeout_s)
    now = int(time.time() * 1000)
    r = {"source_id": src.id, "url": src.url, "tier": src.tier, "kind": src.kind, "doc_check": src.verified,
         "checked_at_utc": DC.iso(now), "latency_ms": p.get("latency_ms"), "http_status": p.get("http_status"),
         "etag": bool((p.get("headers") or {}).get("etag")),
         "last_modified": bool((p.get("headers") or {}).get("last-modified")),
         "content_type": (p.get("headers") or {}).get("content-type"), "ok": False}
    if p.get("failure"):
        r.update(result="CHECK_FAILED", failure=p["failure"])
        return r
    if p.get("http_status") != 200:
        r.update(result="CHECK_FAILED", failure={"stage": "source_http", "http_status": p.get("http_status")})
        return r
    import base64
    body = base64.b64decode(p["body_b64"]) if "body_b64" in p else p.get("body", "").encode()
    try:
        if src.kind == "feed":
            fmt, title, items = parse_feed(body)
            times = [i.published.ms for i in items if i.published.ms]
            r.update(format=fmt, channel_title=title, items=len(items))
        elif src.kind == "ics":
            ents = parse_ics(body)
            times = []
            r.update(format="icalendar", items=len(ents),
                     future_entries=sum(1 for e in ents if e.start.ms and e.start.ms > now))
        elif src.kind == "fomc_html":
            ents = parse_fomc(body)
            times = []
            r.update(format="html (FOMC calendar)", items=len(ents),
                     future_meetings=sum(1 for e in ents if e.end.ms and e.end.ms > now))
        elif src.kind == "binance_page":
            items = parse_binance_page(body)
            times = []
            r.update(format="html page (undocumented structure)", items=len(items))
        elif src.kind == "tether_page":
            items = parse_tether_page(body)
            times = []
            r.update(format="html page (undocumented structure)", items=len(items))
        else:
            return r
    except ParseError as e:
        r.update(result="PARSE_FAILED", failure={"stage": "parse", "kind": e.kind, "detail": e.detail})
        return r
    newest = max(times) if times else None
    r.update(result="OK", ok=True, newest_item_utc=DC.iso(newest) if newest else None,
             newest_item_age_h=round((now - newest) / 3600_000, 1) if newest else None,
             note=("check succeeded; newest item age is reported separately because a source may simply "
                   "not have published recently"))
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="news_agent.check_sources")
    ap.add_argument("--config", default=None)
    ap.add_argument("--report", default="news_sources_report.json")
    ap.add_argument("--only", default=None, help="comma separated source ids")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    srcs = [s for s in enabled_sources(cfg) if s.kind != "binance_ws"]
    if a.only:
        keep = set(a.only.split(","))
        srcs = [s for s in srcs if s.id in keep]
    results = []
    for s in srcs:
        results.append(check(s, cfg))
        time.sleep(0.3)                                   # polite spacing between hosts
    rep = {"tool": "news_agent.check_sources", "checked_at_utc": DC.iso(int(time.time() * 1000)),
           "environment": {"python": sys.version.split()[0], "platform": platform.platform()},
           "binance_ws": "not checked here (needs BINANCE_API_KEY/BINANCE_API_SECRET; runs inside the agent)",
           "fixtures_used": False, "results": results}
    with open(a.report, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=2)
    for r in results:
        f = r.get("failure") or {}
        print(f"{r['source_id']:<28} {r.get('result'):<13} http={r.get('http_status')} "
              f"stage={f.get('stage', '-')} items={r.get('items', '-')} newest={r.get('newest_item_utc', '-')}")
    ok = sum(r["ok"] for r in results)
    print(json.dumps({"ok": ok, "failed": len(results) - ok, "report": a.report}))
    return 0 if ok == len(results) else (2 if ok == 0 else 1)


if __name__ == "__main__":
    sys.exit(main())
